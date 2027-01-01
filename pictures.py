"""Pictures on questions, notices and the task-manager's replies (D-428): what is accepted, checked by content, and
stripped of metadata without a dependency. Stored in the DB's `pictures` table (store.py), written by actions.py
(task.ask, notice.post, inbox.reply), served by inbox_api.py.

In an action's params a picture is {"data": <base64>, "caption": <str or None>} (JSON, like every param); the bytes
never go into the audit log, a proposal or the DB-error fallback file (redact).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import stat
from typing import Any, Mapping

MAX_BYTES = 2 * 1024 * 1024        # per picture, as handed in
MAX_COUNT = 6                      # per question, notice or reply
CAPTION_MAX = 200
# a browser unpacks about 4 bytes a pixel, however small the file: a crafted one would stall the owner's phone
MAX_SIDE = 32767
MAX_PIXELS = 40_000_000
PNG_SIG = b"\x89PNG\r\n\x1a\n"
# PNG chunks kept: what the image needs to look the same (colour, transparency, size, animation); text, time,
# EXIF and private chunks go
PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT", b"bKGD",
            b"pHYs", b"cICP", b"acTL", b"fcTL", b"fdAT"}
WEBP_KEEP = {b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP"}
WEBP_EXIF_XMP = 0x08 | 0x04        # the VP8X flags of the two dropped chunks


class PictureError(ValueError):
    pass


def sniff(data: bytes) -> str:
    """The mime type by content (never by file name); anything but png, jpeg and webp is refused."""
    if data.startswith(PNG_SIG):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise PictureError("not a png, jpeg or webp picture (checked by content)")


def dimensions(data: bytes) -> tuple[int, int] | None:
    """(width, height) as a stored picture is shown (a jpeg's EXIF turn applied), from its own header; `data` may
    be only its beginning. None: not in there."""
    if data.startswith(PNG_SIG):
        if len(data) < 24:
            return None
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data.startswith(b"\xff\xd8\xff"):
        at, turned = 2, False
        while at + 9 <= len(data) and data[at] == 0xff:
            marker = data[at + 1]
            end = at + 2 + int.from_bytes(data[at + 2:at + 4], "big")
            if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
                height, width = int.from_bytes(data[at + 5:at + 7], "big"), int.from_bytes(data[at + 7:at + 9], "big")
                return (height, width) if turned else (width, height)
            if marker == 0xe1 and data[at + 4:at + 10] == b"Exif\0\0":
                turned = _orientation(data[at + 4:end]) >= 5
            at = end
        return None
    at = 12
    while data[:4] == b"RIFF" and at + 18 <= len(data):
        kind, n = data[at:at + 4], int.from_bytes(data[at + 4:at + 8], "little")
        body = data[at + 8:at + 18]
        if kind == b"VP8X":
            return 1 + int.from_bytes(body[4:7], "little"), 1 + int.from_bytes(body[7:10], "little")
        if kind == b"VP8 ":
            return int.from_bytes(body[6:8], "little") & 0x3fff, int.from_bytes(body[8:10], "little") & 0x3fff
        if kind == b"VP8L":
            bits = int.from_bytes(body[1:5], "little")
            return 1 + (bits & 0x3fff), 1 + (bits >> 14 & 0x3fff)
        at += 8 + n + n % 2
    return None


def _size(width: int, height: int) -> None:
    """The picture's size as its own header says it."""
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and width * height <= MAX_PIXELS):
        raise PictureError(f"size {width}x{height} is not accepted (at most {MAX_SIDE} a side and "
                           f"{MAX_PIXELS // 1_000_000} megapixels)")


def _png(data: bytes) -> bytes:
    out, at, seen = [PNG_SIG], len(PNG_SIG), []
    while at < len(data):
        head = data[at:at + 8]
        end = at + 12 + int.from_bytes(head[:4], "big")
        if len(head) < 8 or end > len(data):
            raise PictureError("broken png: a chunk runs past the end")
        kind = head[4:]
        if kind == b"IHDR":
            if end - at != 25:
                raise PictureError("broken png: header chunk of the wrong size")
            _size(int.from_bytes(data[at + 8:at + 12], "big"), int.from_bytes(data[at + 12:at + 16], "big"))
        if kind in PNG_KEEP:
            out.append(data[at:end])
            seen.append(kind)
        elif not kind[:1].islower():          # an unknown chunk the picture can't be read without
            raise PictureError("broken png: unknown critical chunk")
        at = end
        if kind == b"IEND":
            break                             # anything after the end is dropped
    if seen[:1] != [b"IHDR"] or b"IDAT" not in seen or seen[-1:] != [b"IEND"]:
        raise PictureError("broken png: header, data or end chunk missing")
    return b"".join(out)


def _orientation(exif: bytes) -> int:
    """The EXIF orientation (1 to 8) of an APP1 payload, 1 when it has none or can't be read."""
    tiff = exif[6:]
    order = {b"II": "little", b"MM": "big"}.get(tiff[:2])
    if not exif.startswith(b"Exif\0\0") or order is None:
        return 1

    def num(at: int, n: int) -> int:
        return int.from_bytes(tiff[at:at + n], "little" if order == "little" else "big")

    ifd = num(4, 4)
    for i in range(num(ifd, 2)):
        at = ifd + 2 + 12 * i
        if at + 12 > len(tiff):
            break
        if num(at, 2) == 0x0112:
            value = num(at + 8, 2)
            return value if 1 <= value <= 8 else 1
    return 1


def _orientation_segment(value: int) -> bytes:
    """An APP1 holding only the orientation, so a phone photo stays upright once its EXIF is gone."""
    body = (b"Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01" + value.to_bytes(2, "big") +
            b"\0\0\0\0\0\0")
    return b"\xff\xe1" + (len(body) + 2).to_bytes(2, "big") + body


def _scan_end(data: bytes, at: int) -> int:
    """Where the compressed data that starts at `at` ends: the next marker (not a stuffed 0xFF, not a restart)."""
    while True:
        at = data.find(b"\xff", at)
        if at < 0 or at + 1 >= len(data):
            raise PictureError("broken jpeg: no end marker")
        nxt = data[at + 1]
        if nxt == 0xff:
            at += 1
        elif nxt == 0 or 0xd0 <= nxt <= 0xd7:
            at += 2
        else:
            return at


def _jpeg(data: bytes) -> bytes:
    out, at, orientation, scanned, framed = [], 2, 1, False, False
    while True:
        if at + 1 >= len(data) or data[at] != 0xff:
            raise PictureError("broken jpeg: a marker is missing")
        marker = data[at + 1]
        if marker == 0xff:                                  # fill byte
            at += 1
            continue
        if marker == 0xd9:                                  # end: anything after it is dropped (appended files)
            break
        if marker == 0x01 or 0xd0 <= marker <= 0xd8:
            raise PictureError("broken jpeg: a marker out of place")
        end = at + 2 + int.from_bytes(data[at + 2:at + 4], "big")
        if end < at + 4 or end > len(data):
            raise PictureError("broken jpeg: a segment runs past the end")
        body = data[at + 4:end]
        if marker == 0xe1 and body.startswith(b"Exif\0\0"):
            orientation = _orientation(body)
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):     # start of frame: the size
            if len(body) < 5:
                raise PictureError("broken jpeg: frame header too short")
            _size(int.from_bytes(body[3:5], "big"), int.from_bytes(body[1:3], "big"))
            framed = True
        # kept: every coding segment, JFIF (APP0; not JFXX, which can hold another jpeg), a colour profile (APP2)
        # and Adobe's colour flag (APP14)
        keep = (marker != 0xfe and not 0xe0 <= marker <= 0xef) or (
            marker == 0xe0 and body.startswith(b"JFIF\0")) or (
            marker == 0xe2 and body.startswith(b"ICC_PROFILE\0")) or (marker == 0xee and body.startswith(b"Adobe"))
        if keep:
            out.append(data[at:end])
        if marker == 0xda:
            scanned = True
            stop = _scan_end(data, end)
            out.append(data[end:stop])
            end = stop
        at = end
    if not (framed and scanned):
        raise PictureError("broken jpeg: no image data")
    if orientation != 1:
        first = 1 if out and out[0][1] == 0xe0 else 0
        out.insert(first, _orientation_segment(orientation))
    return b"\xff\xd8" + b"".join(out) + b"\xff\xd9"


def _webp_size(kind: bytes, body: bytes) -> None:
    """Check the size in a VP8X (canvas), VP8 (lossy) or VP8L (lossless) chunk's header."""
    if kind == b"VP8X" and len(body) >= 10:
        _size(1 + int.from_bytes(body[4:7], "little"), 1 + int.from_bytes(body[7:10], "little"))
    elif kind == b"VP8 " and len(body) >= 10 and body[3:6] == b"\x9d\x01\x2a":
        _size(int.from_bytes(body[6:8], "little") & 0x3fff, int.from_bytes(body[8:10], "little") & 0x3fff)
    elif kind == b"VP8L" and len(body) >= 5 and body[0] == 0x2f:
        bits = int.from_bytes(body[1:5], "little")
        _size(1 + (bits & 0x3fff), 1 + (bits >> 14 & 0x3fff))
    else:
        raise PictureError("broken webp: an image header can't be read")


def _webp(data: bytes) -> bytes:
    size = 8 + int.from_bytes(data[4:8], "little")
    if size > len(data):
        raise PictureError("broken webp: shorter than its header says")
    out, at, image = [], 12, False
    while at + 8 <= size:
        kind, n = data[at:at + 4], int.from_bytes(data[at + 4:at + 8], "little")
        if at + 8 + n > size:
            raise PictureError("broken webp: a chunk runs past the end")
        body = data[at + 8:at + 8 + n]
        if kind in (b"VP8X", b"VP8 ", b"VP8L"):
            _webp_size(kind, body)
        if kind == b"VP8X":
            body = bytes([body[0] & ~WEBP_EXIF_XMP]) + body[1:]
        if kind in WEBP_KEEP:
            out.append(kind + n.to_bytes(4, "little") + body + b"\0" * (n % 2))
            image = image or kind in (b"VP8 ", b"VP8L", b"ANMF")
        at += 8 + n + n % 2
    if not image:
        raise PictureError("broken webp: no image data")
    rest = b"WEBP" + b"".join(out)
    return b"RIFF" + len(rest).to_bytes(4, "little") + rest


STRIP = {"image/png": _png, "image/jpeg": _jpeg, "image/webp": _webp}


def _caption(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PictureError("a picture's caption must be text")
    text = " ".join(value.split())
    if len(text) > CAPTION_MAX:
        raise PictureError(f"a picture's caption is too long ({len(text)} > {CAPTION_MAX} characters)")
    return text or None


def prepare(items: Any) -> list[dict[str, Any]]:
    """An action's `pictures` param (None or a list of {"data", "caption"}) checked and stripped:
    [{"mime", "data" (bytes), "sha256", "caption"}]. Raises PictureError; nothing is skipped."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise PictureError("pictures must be a list")
    if len(items) > MAX_COUNT:
        raise PictureError(f"too many pictures ({len(items)} > {MAX_COUNT})")
    out = []
    for n, item in enumerate(items, 1):
        if not isinstance(item, Mapping) or set(item) - {"data", "caption"} or not isinstance(item.get("data"), str):
            raise PictureError(f"picture {n} must be {{'data': base64 text, 'caption': text}}")
        try:
            raw = base64.b64decode(item["data"], validate=True)
        except (binascii.Error, ValueError):
            raise PictureError(f"picture {n} is not valid base64") from None
        if len(raw) > MAX_BYTES:
            raise PictureError(f"picture {n} is too big ({len(raw)} > {MAX_BYTES} bytes)")
        try:
            mime = sniff(raw)
            clean = STRIP[mime](raw)
        except PictureError as e:
            raise PictureError(f"picture {n}: {e}") from None
        out.append({"mime": mime, "data": clean, "sha256": hashlib.sha256(clean).hexdigest(),
                    "caption": _caption(item.get("caption"))})
    return out


def from_file(path: str, caption: str | None = None) -> dict[str, Any]:
    """The `pictures` param's entry for a file of the caller (CLI --image). A plain file within the size limit
    only (checked before reading)."""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise PictureError(f"{path}: not a file")
        if st.st_size > MAX_BYTES:
            raise PictureError(f"{path}: too big ({st.st_size} > {MAX_BYTES} bytes)")
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError as e:
        raise PictureError(f"{path}: {e.strerror or e}") from None
    return {"data": base64.b64encode(raw).decode("ascii"), "caption": caption}


def redact(params: Mapping[str, Any]) -> Mapping[str, Any]:
    """`params` for a record (proposal, DB-error fallback file): each picture's data named by size and sha256."""
    items = params.get("pictures")
    if items is None:
        return params
    brief = []
    for item in items if isinstance(items, list) else [items]:
        data = item.get("data") if isinstance(item, Mapping) else None
        brief.append({"caption": str(item.get("caption"))[:CAPTION_MAX] if isinstance(item, Mapping) else None,
                      "chars": len(str(data)), "sha256": hashlib.sha256(str(data).encode()).hexdigest()})
    return {**params, "pictures": brief}
