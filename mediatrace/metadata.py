"""EXIF, XMP, GPS, embedded thumbnail and hidden trailing data."""

import io
import math
import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
from PIL import ExifTags, Image, ImageOps

from mediatrace.containers import trailing_data
from mediatrace.models import Evidence, Finding, Result

EXIF_IFD, GPS_IFD = 0x8769, 0x8825
THUMB_OFFSET, THUMB_LENGTH = 513, 514
THUMB_DIFF_LIMIT = 0.18  # mean absolute difference, 0..1, after normalisation
EDITORS = ("photoshop", "gimp", "lightroom", "snapseed", "picsart", "canva", "affinity", "pixelmator", "facetune", "capcut")
WANTED = ("Make", "Model", "LensModel", "Software", "DateTime", "DateTimeOriginal", "DateTimeDigitized",
          "OffsetTimeOriginal", "Artist", "Copyright", "ImageDescription", "ExposureTime", "FNumber",
          "ISOSpeedRatings", "FocalLength", "Orientation")
SIGNATURES = ((b"PK\x03\x04", "ZIP archive"), (b"Rar!", "RAR archive"), (b"7z\xbc\xaf", "7-Zip archive"),
              (b"%PDF", "PDF document"), (b"MZ", "Windows program"), (b"\xff\xd8\xff", "another JPEG (normal for some phones)"))


def clean(value: Any, limit: int = 500) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return "".join(c for c in str(value) if c.isprintable()).strip()[:limit]


def parse_exif_time(text: str, offset: str = "") -> datetime | None:
    """EXIF time has no zone unless an offset tag exists; naive result = unknown zone."""
    try:
        parsed = datetime.strptime(text[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    if parsed.year < 1900:  # a broken clock value, and too early for timezone maths
        return None
    match = re.fullmatch(r"([+-])(\d\d):(\d\d)", offset.strip())
    if not match:
        return parsed
    delta = timedelta(hours=int(match[2]), minutes=int(match[3]))
    try:
        return parsed.replace(tzinfo=timezone(-delta if match[1] == "-" else delta))
    except ValueError:
        return parsed


def gps_position(gps: dict[int, Any]) -> tuple[float, float] | None:
    def degrees(values: Any, ref: Any, negative: str) -> float:
        d, m, s = (float(v) for v in values)
        total = d + m / 60 + s / 3600
        return -total if clean(ref).upper().startswith(negative) else total

    try:
        lat, lon = degrees(gps[2], gps.get(1), "S"), degrees(gps[4], gps.get(3), "W")
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90 or abs(lon) > 180:
        return None
    return None if lat == lon == 0 else (round(lat, 6), round(lon, 6))


def gps_time(gps: dict[int, Any]) -> datetime | None:
    """GPS time comes from satellites in UTC, so it is harder to get wrong by accident."""
    try:
        day = datetime.strptime(clean(gps[29]), "%Y:%m:%d").replace(tzinfo=timezone.utc)
        h, m, s = (float(v) for v in gps[7])
        return day + timedelta(hours=h, minutes=m, seconds=s)
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None


def _thumbnail_span(tiff: bytes) -> tuple[int, int] | None:
    """Find the preview through the second TIFF directory (IFD1).

    Pillow's get_ifd(IFD1) returned nothing for valid files, so this walks the bytes.
    """
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return None
    try:
        first = struct.unpack_from(order + "I", tiff, 4)[0]
        entries = struct.unpack_from(order + "H", tiff, first)[0]
        second = struct.unpack_from(order + "I", tiff, first + 2 + entries * 12)[0]
        if second == 0:
            return None
        count = struct.unpack_from(order + "H", tiff, second)[0]
        tags = {}
        for index in range(count):
            tag, _, _, value = struct.unpack_from(order + "HHII", tiff, second + 2 + index * 12)
            tags[tag] = value
        return tags[THUMB_OFFSET], tags[THUMB_LENGTH]
    except (struct.error, KeyError):
        return None


def extract_thumbnail(image: Image.Image) -> Image.Image | None:
    raw = image.info.get("exif", b"")
    tiff = raw[6:] if raw.startswith(b"Exif\0\0") else raw
    span = _thumbnail_span(tiff)
    if span is None:
        return None
    try:
        thumb = Image.open(io.BytesIO(tiff[span[0]:sum(span)]), formats=["JPEG"])
        if thumb.width * thumb.height > 4_000_000:
            return None
        return thumb.convert("RGB")
    except Exception:  # a broken thumbnail is common and not evidence
        return None


def thumbnail_difference(main: Image.Image, thumb: Image.Image) -> float:
    """0 = same picture. Letterbox bars are common, so the thumb is trimmed to the photo's shape."""
    fitted = ImageOps.fit(thumb, _fit_size(thumb.size, main.width / main.height))

    def normal(picture: Image.Image) -> np.ndarray:
        grey = np.asarray(picture.convert("L").resize((32, 32), Image.Resampling.BOX), dtype=np.float64) / 255
        return grey - grey.mean()

    return float(np.abs(normal(main) - normal(fitted)).mean() * 2)


def _fit_size(size: tuple[int, int], ratio: float) -> tuple[int, int]:
    width, height = size
    if width / height > ratio:
        return max(1, round(height * ratio)), height
    return width, max(1, round(width / ratio))
