"""EXIF, XMP, GPS, embedded thumbnail and hidden trailing data."""

import io
import math
import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
from PIL import ExifTags, Image, ImageOps

from mediatrace import cameras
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


def read_xmp(data: bytes) -> str:
    """Return the raw XMP text. It is only searched, never parsed as XML (no XXE)."""
    start = data.find(b"<x:xmpmeta")
    end = data.find(b"</x:xmpmeta>", start)
    return data[start:end + 12].decode("utf-8", "replace") if 0 <= start < end else ""


def _trailing_finding(data: bytes) -> Finding | None:
    extra = trailing_data(data)
    if len(extra) < 64 or not extra.strip(b"\0"):
        return None
    kind = next((name for magic, name in SIGNATURES if extra.startswith(magic)), "unrecognised data")
    if extra[4:8] == b"ftyp":
        kind = "a video clip (normal for motion photos)"
    level = "notice" if "normal" in kind else "warning"
    return Finding(level, "Extra data after the image ends", f"{len(extra):,} bytes follow the image: {kind}.",
                   "Some phones and apps add harmless data here. Do not open extracted content on your main machine.")


def _edit_findings(tags: dict[str, Any], size: tuple[int, int], taken: datetime | None, xmp: str) -> list[Finding]:
    """Signs that the metadata itself was touched. Camera dates are easy to forge, so look for slips."""
    found = []
    model = clean(tags.get("Model", ""))
    if taken and cameras.too_early(model, taken.date()):
        found.append(Finding("warning", "Photo is dated before its camera was sold",
                             f"Dated {taken:%Y-%m-%d}, but the {model} went on sale on {cameras.first_sold(model)}.",
                             "A wrong camera clock can cause this. So can an edited date."))
    if "Image::ExifTool" in xmp:
        found.append(Finding("warning", "Metadata was written by an editing tool", "The file carries the mark of ExifTool.",
                             "Photographers and archives use it too. Do not rely on the dates or GPS in this file."))
    try:
        recorded = {int(tags["ExifImageWidth"]), int(tags["ExifImageHeight"])}
    except (KeyError, TypeError, ValueError):
        recorded = set()
    if recorded and 0 not in recorded and recorded != set(size):
        found.append(Finding("notice", "Picture size changed after capture",
                             f"The camera recorded {' x '.join(map(str, sorted(recorded, reverse=True)))}, the file is {size[0]} x {size[1]}.",
                             "Cropping or resizing does this. The camera data may no longer describe this picture."))
    return found


def _time_findings(times: dict[str, datetime | None]) -> list[Finding]:
    found = []
    taken, changed = times["taken"], times["modified"]
    if taken and changed and changed.replace(tzinfo=None) < taken.replace(tzinfo=None) - timedelta(minutes=1):
        found.append(Finding("warning", "File changed before it was taken",
                             f"Modified {changed}, but captured {taken}.", "Wrong camera clocks also cause this."))
    horizon = datetime.now() + timedelta(days=1)
    if taken and taken.replace(tzinfo=None) > horizon:
        found.append(Finding("warning", "Capture time is in the future", str(taken), "Usually a wrong camera clock."))
    gps = times["gps"]
    if taken and gps:
        gap = abs((taken if taken.tzinfo else taken.replace(tzinfo=timezone.utc)) - gps)
        limit = timedelta(minutes=10) if taken.tzinfo else timedelta(hours=14, minutes=10)
        if gap > limit:
            found.append(Finding("warning", "Camera clock and GPS clock disagree", f"They differ by {gap}.",
                                 "An old GPS fix or a wrong camera clock can explain it."))
    return found


def analyze(evidence: Evidence) -> Result:
    data = evidence.path.read_bytes()
    with Image.open(evidence.path) as image:
        exif = image.getexif()
        merged = {**dict(exif), **exif.get_ifd(EXIF_IFD)}
        gps = exif.get_ifd(GPS_IFD)
        tags = {ExifTags.TAGS.get(key, str(key)): value for key, value in merged.items()}
        size = image.size
        thumb = extract_thumbnail(image)
        # Some cameras store the preview already turned upright, others do not.
        views = (image.convert("RGB"), ImageOps.exif_transpose(image).convert("RGB")) if thumb else ()
        difference = min((thumbnail_difference(view, thumb) for view in views), default=None)

    offset = clean(tags.get("OffsetTimeOriginal", ""))
    times = {"taken": parse_exif_time(clean(tags.get("DateTimeOriginal", "")), offset),
             "modified": parse_exif_time(clean(tags.get("DateTime", ""))), "gps": gps_time(gps)}
    position = gps_position(gps)
    facts: dict[str, Any] = {"dimensions": f"{size[0]} x {size[1]}"}
    facts |= {name: clean(tags[name]) for name in WANTED if name in tags}
    facts |= {f"{key}_time": value.isoformat() for key, value in times.items() if value}
    if position:
        facts["gps"] = list(position)

    findings = [*_time_findings(times), *_edit_findings(tags, size, times["taken"], read_xmp(data))]
    if not tags:
        findings.append(Finding("info", "No camera metadata", "The file holds no EXIF data.",
                                "Normal for social media and chat apps, which strip it. Not a sign of editing."))
    if position:
        findings.append(Finding("notice", "GPS position inside file", f"{position[0]}, {position[1]}",
                                "GPS tags are easy to edit. Confirm with what the picture shows. This may be a private home."))
    editor = next((name for name in EDITORS if name in facts.get("Software", "").lower()), None)
    if editor:
        findings.append(Finding("notice", "Saved by editing software", facts["Software"],
                                "Cropping or colour fixes leave the same mark as heavy edits."))
    if difference is not None:
        facts["thumbnail_difference"] = round(difference, 3)
    artifacts: tuple[str, ...] = ()
    if thumb:
        thumb.save(evidence.out_dir / "thumbnail.png")
        artifacts = ("thumbnail.png",)
    if difference is not None and difference > THUMB_DIFF_LIMIT:
        findings.append(Finding("warning", "Hidden thumbnail shows a different picture",
                                "The small preview saved in the file does not match the full image. Compare them by eye.",
                                "Cropping, rotation or a buggy app can cause this too."))
    if extra := _trailing_finding(data):
        findings.append(extra)
    return Result("metadata", findings=tuple(findings), facts=facts, artifacts=artifacts)
