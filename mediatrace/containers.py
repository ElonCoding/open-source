"""Byte-level walkers for JPEG and PNG. They see what image decoders ignore."""

import struct
from collections.abc import Iterator

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8"


def jpeg_segments(data: bytes) -> Iterator[tuple[int, int, int]]:
    """Yield (marker, payload_start, payload_end) up to and including EOI."""
    pos = 2
    while pos + 2 <= len(data):
        if data[pos] != 0xFF:
            return
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker == 0xD9:
            yield marker, pos + 2, pos + 2
            return
        if pos + 4 > len(data):
            return
        length = struct.unpack_from(">H", data, pos + 2)[0]
        if length < 2:
            return
        end = pos + 2 + length
        yield marker, pos + 4, end
        pos = _skip_scan(data, end) if marker == 0xDA else end


def _skip_scan(data: bytes, pos: int) -> int:
    """Skip entropy-coded data to the next real marker."""
    while True:
        pos = data.find(b"\xff", pos)
        if pos < 0 or pos + 1 >= len(data):
            return len(data)
        following = data[pos + 1]
        if following == 0 or 0xD0 <= following <= 0xD7:
            pos += 2
            continue
        if following == 0xFF:
            pos += 1
            continue
        return pos


def png_chunks(data: bytes) -> Iterator[tuple[bytes, int, int]]:
    """Yield (type, payload_start, payload_end) up to and including IEND."""
    pos = 8
    while pos + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + length
        if end + 4 > len(data):
            return
        yield kind, pos + 8, end
        if kind == b"IEND":
            return
        pos = end + 4


def trailing_data(data: bytes) -> bytes:
    """Bytes stored after the image officially ends."""
    if data.startswith(JPEG_MAGIC):
        ends = [end for marker, _, end in jpeg_segments(data) if marker == 0xD9]
    elif data.startswith(PNG_MAGIC):
        ends = [end + 4 for kind, _, end in png_chunks(data) if kind == b"IEND"]
    else:
        return b""
    return data[ends[0]:] if ends else b""


def has_c2pa(data: bytes) -> bool:
    """Detect an embedded C2PA manifest store. Does NOT validate signatures."""
    if data.startswith(JPEG_MAGIC):
        return any(marker == 0xEB and b"c2pa" in data[a:b] for marker, a, b in jpeg_segments(data))
    if data.startswith(PNG_MAGIC):
        return any(kind == b"caBX" for kind, _, _ in png_chunks(data))
    return b"jumb" in data and b"c2pa" in data
