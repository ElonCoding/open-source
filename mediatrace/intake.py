"""Input validation: nothing reaches a decoder before passing through here."""

import hashlib
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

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


def check_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        valid = parts.scheme in {"http", "https"} and bool(parts.hostname)
    except ValueError:
        valid = False
    if not valid or len(url) > 2000:
        raise MediaTraceError("Source URL must be a normal http(s) address.", "source_url")
    return url


NUMBER = r"([+-]?\d{1,3}(?:\.\d+)?)"
PLACE_PATTERNS = tuple(re.compile(pattern) for pattern in (
    rf"[?&]mlat={NUMBER}&mlon={NUMBER}",             # OpenStreetMap marker
    rf"!3d{NUMBER}!4d{NUMBER}",                      # Google Maps pin
    rf"[?&](?:q|ll|query|destination)=(?:loc:)?{NUMBER},\s*{NUMBER}",
    rf"@{NUMBER},{NUMBER}",                          # Google Maps view centre
    rf"#map=[\d.]+/{NUMBER}/{NUMBER}",               # OpenStreetMap view centre
    rf"^{NUMBER}\s*[,;\s]\s*{NUMBER}$",
))
COMPASS = re.compile(r"^(\d{1,2}(?:\.\d+)?)\s*°?\s*([NS])[,;\s]+(\d{1,3}(?:\.\d+)?)\s*°?\s*([EW])$", re.I)


def parse_place(text: str) -> tuple[str, str]:
    """Turn pasted coordinates or a full map link into (latitude, longitude) text. Never goes online."""
    text = unquote(text.strip())[:2000]
    if not text:
        return "", ""
    if match := COMPASS.match(text):
        north, east = match[2].upper() == "N", match[4].upper() == "E"
        return ("" if north else "-") + match[1], ("" if east else "-") + match[3]
    for pattern in PLACE_PATTERNS:
        if match := pattern.search(text):
            return match[1], match[2]
    raise MediaTraceError("Place must be coordinates such as 28.6139, 77.2090, or a full map link. "
                          "Short links cannot be read offline.", "place")


def _coordinate(text: str, limit: float, label: str, field: str = "place") -> float | None:
    if not text.strip():
        return None
    try:
        value = float(text)
    except ValueError as exc:
        raise MediaTraceError(f"{label} must be a number.", field) from exc
    if not math.isfinite(value) or abs(value) > limit:
        raise MediaTraceError(f"{label} must be between -{limit:g} and {limit:g}.", field)
    return value


def parse_claim(
    date: str = "", time: str = "", utc_offset: str = "", lat: str = "", lon: str = "",
    light: str = "unknown", source_url: str = "", note: str = "",
) -> Claim:
    """Build a Claim from raw form or command-line text."""
    latitude, longitude = _coordinate(lat, 90, "Latitude"), _coordinate(lon, 180, "Longitude")
    if (latitude is None) != (longitude is None):
        raise MediaTraceError("Give both latitude and longitude, or neither.", "place")
    when, zone_known = None, True
    if time.strip() and not re.fullmatch(r"\d\d:\d\d(:\d\d)?", time.strip()):
        raise MediaTraceError("Time must be HH:MM. Put the UTC offset in its own field.", "time")
    if time.strip() and not date.strip():
        raise MediaTraceError("A claimed time needs a claimed date.", "date")
    if date.strip():
        offset = _coordinate(utc_offset, 14, "UTC offset", "utc_offset")
        zone_known = offset is not None
        if offset is None:
            offset = round(longitude / 15) if longitude is not None else 0  # solar guess; checks widen their margins
        try:
            when = datetime.fromisoformat(f"{date.strip()}T{time.strip() or '12:00'}")
        except ValueError as exc:
            raise MediaTraceError("Date must be YYYY-MM-DD and time HH:MM.", "date") from exc
        if not 1826 <= when.year <= 9000:
            raise MediaTraceError("Claimed year is out of range.", "date")
        when = when.replace(tzinfo=timezone(timedelta(hours=offset)))
    if light not in {"day", "night", "unknown"}:
        raise MediaTraceError("Light must be day, night or unknown.", "light")
    return Claim(when, bool(time.strip()), zone_known, latitude, longitude, light, check_url(source_url), note.strip()[:2000])
