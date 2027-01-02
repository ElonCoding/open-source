"""Input validation: nothing reaches a decoder before passing through here."""

import hashlib
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from mediatrace.containers import jpeg_segments
from mediatrace.models import Claim, MediaTraceError

MAX_BYTES = 500 * 1024 * 1024
MAX_IMAGE_BYTES = 100 * 1024 * 1024
MAX_PIXELS = 60_000_000
MAX_JPEG_SCANS = 100  # normal files have 1 to 12; thousands make decoding take hours
START_OF_SCAN = 0xDA
IMAGE_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "TIFF": "tif", "GIF": "gif", "BMP": "bmp"}
CHUNK = 1024 * 1024


def hash_file(path: Path) -> tuple[str, str]:
    sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), md5.hexdigest()


def sniff_video(head: bytes) -> str | None:
    """Recognise containers by magic bytes.

    Playlists and other text formats are never accepted: ffmpeg would follow
    URLs or local paths written inside them.
    """
    if head[4:8] == b"ftyp":
        return "mov" if head[8:10] == b"qt" else "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "mkv"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    return None


def identify(path: Path) -> tuple[str, str]:
    """Return (kind, extension) from file content, never from the file name."""
    size = path.stat().st_size
    if size == 0:
        raise MediaTraceError("File is empty.")
    if size > MAX_BYTES:
        raise MediaTraceError(f"File is over the {MAX_BYTES // CHUNK} MB limit.")
    with path.open("rb") as handle:
        head = handle.read(64)
    # HEIC/AVIF share the ftyp box with MP4 but are still images.
    if head[4:8] == b"ftyp" and head[8:12] in {b"heic", b"heix", b"mif1", b"msf1", b"avif"}:
        raise MediaTraceError("HEIC/AVIF is not supported yet. Keep the original and convert a copy to PNG.")
    if video := sniff_video(head):
        return "video", video
    if size > MAX_IMAGE_BYTES:
        raise MediaTraceError(f"Image is over the {MAX_IMAGE_BYTES // CHUNK} MB limit.")
    try:
        with Image.open(path, formats=list(IMAGE_FORMATS)) as image:
            width, height = image.size
            fmt = image.format
    except Exception as exc:  # decoders raise many types on hostile input
        raise MediaTraceError("Not a supported image or video file.") from exc
    if width * height > MAX_PIXELS:
        raise MediaTraceError(f"Image is over the {MAX_PIXELS // 1_000_000} megapixel limit.")
    if fmt == "JPEG":
        scans = sum(marker == START_OF_SCAN for marker, _, _ in jpeg_segments(path.read_bytes()))
        if scans > MAX_JPEG_SCANS:
            raise MediaTraceError("JPEG has an abnormal structure that would stall the decoder.")
    return "image", IMAGE_FORMATS[fmt]
