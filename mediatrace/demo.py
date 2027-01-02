"""Synthetic sample files. Nothing here shows a real person, place or event."""

import io
import struct
import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

SIZE = (1200, 800)


def scene(seed: int = 1, size: tuple[int, int] = SIZE) -> np.ndarray:
    """A random textured landscape with unique detail everywhere."""
    rng = np.random.default_rng(seed)
    width, height = size
    picture = np.zeros((height, width, 3), np.float32)
    for cells in (4, 12, 40, 120):
        grid = rng.normal(0, 1, (cells * height // width + 1, cells, 3)).astype(np.float32)
        picture += cv2.resize(grid, size, interpolation=cv2.INTER_CUBIC) * 30
    picture = np.clip(picture + 125, 0, 255).astype(np.uint8).copy()
    for _ in range(110):
        x, y = (int(rng.integers(0, side)) for side in size)
        w, h = (int(v) for v in rng.integers(10, 90, 2))
        colour = tuple(int(v) for v in rng.integers(0, 255, 3))
        if rng.random() < 0.5:
            cv2.rectangle(picture, (x, y), (x + w, y + h), colour, -1)
        else:
            cv2.ellipse(picture, (x, y), (w, h), float(rng.integers(0, 180)), 0, 360, colour, 3)
    return np.clip(picture + rng.normal(0, 4, picture.shape), 0, 255).astype(np.uint8)


def jpeg_bytes(rgb: np.ndarray, quality: int = 92, **options) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, "JPEG", quality=quality, **options)
    return buffer.getvalue()


def camera_exif(taken: str, lat: float, lon: float, software: str = "") -> Image.Exif:
    def dms(value: float) -> tuple[float, float, float]:
        value = abs(value)
        return float(int(value)), float(int(value * 60 % 60)), round(value * 3600 % 60, 2)

    exif = Image.Exif()
    exif[0x010F], exif[0x0110], exif[0x0132] = "DemoCam", "Model One", taken
    if software:
        exif[0x0131] = software
    exif.get_ifd(0x8769)[0x9003] = taken
    exif.get_ifd(0x8825).update({1: "S" if lat < 0 else "N", 2: dms(lat), 3: "W" if lon < 0 else "E", 4: dms(lon)})
    return exif


def splice(base: np.ndarray, donor: np.ndarray, quality: int = 64) -> np.ndarray:
    """Paste a region that has its own, lower-quality JPEG history."""
    old = np.asarray(Image.open(io.BytesIO(jpeg_bytes(donor, quality, subsampling=0))))
    result = base.copy()
    result[240:560, 480:880] = old[240:560, 480:880]
    return result


def copy_move(base: np.ndarray) -> np.ndarray:
    result = base.copy()
    result[500:720, 820:1080] = base[90:310, 130:390]
    return result


def screenshot_of_crop(base: np.ndarray) -> np.ndarray:
    """A small part of the picture, colour-filtered, inside a phone-style page."""
    part = cv2.resize(base[300:560, 400:790], None, fx=1.6, fy=1.6, interpolation=cv2.INTER_CUBIC)
    tinted = np.clip(part * np.array([0.7, 1.0, 1.25]) + 8, 0, 255).astype(np.uint8)
    height, width = tinted.shape[:2]
    page = np.full((height * 2, width + 60, 3), 246, np.uint8)
    page[height // 2:height // 2 + height, 30:30 + width] = tinted
    return page


def thumbnail_exif(thumb: bytes) -> bytes:
    """Minimal EXIF block holding only an embedded preview."""
    entries = [(0x0103, 3, 6), (0x0201, 4, 56), (0x0202, 4, len(thumb))]
    first = struct.pack("<2sHI", b"II", 42, 8) + struct.pack("<HI", 0, 14)
    second = struct.pack("<H", 3) + b"".join(struct.pack("<HHII", tag, kind, 1, value) for tag, kind, value in entries)
    body = first + second + struct.pack("<I", 0)
    return b"Exif\0\0" + body.ljust(56, b"\0") + thumb


def _video(path: Path, pictures: list[np.ndarray]) -> None:
    """Three still scenes, one second each, made with the ffmpeg command line."""
    raw = b"".join(cv2.resize(p, (640, 426)).tobytes() * 10 for p in pictures)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "640x426", "-r", "10",
                    "-i", "-", "-pix_fmt", "yuv420p", "-metadata", "creation_time=2021-05-01T10:00:00Z", str(path)],
                   input=raw, check=True, timeout=120)


def create(folder: Path) -> list[tuple[Path, str]]:
    folder.mkdir(parents=True, exist_ok=True)
    original, other = scene(1), scene(2)
    made = []

    def add(name: str, data: bytes, hint: str) -> None:
        (folder / name).write_bytes(data)
        made.append((folder / name, hint))

    exif = camera_exif("2019:08:14 15:20:00", 28.6139, 77.2090)
    add("1_old_photo.jpg", jpeg_bytes(original, exif=exif), "Claim date 2026-12-30, place 19.07, 72.87. Expect: old media, wrong place.")
    small = np.asarray(Image.fromarray(original).resize((600, 400)))
    add("2_repost_no_metadata.jpg", jpeg_bytes(small, 70), "Check after file 1 with date 2026-12-30. Expect: same media, camera time 2019 in the first copy.")
    add("3_spliced.jpg", jpeg_bytes(splice(original, other), 95, subsampling=0), "Expect: one area has a different save history.")
    add("4_copy_move.jpg", jpeg_bytes(copy_move(original)), "Expect: same detail appears twice.")
    info, buffer = PngInfo(), io.BytesIO()
    info.add_text("parameters", "a city street\nSteps: 20, Sampler: Euler a, CFG scale: 7, Seed: 42")
    Image.fromarray(other).save(buffer, "PNG", pnginfo=info)
    add("5_ai_label.png", buffer.getvalue(), "Expect: file is labelled as AI-made.")
    preview = jpeg_bytes(np.asarray(Image.fromarray(other).resize((160, 107))), 80)
    add("6_hidden_thumbnail.jpg", jpeg_bytes(original, exif=thumbnail_exif(preview)), "Expect: hidden thumbnail shows a different picture.")
    add("8_screenshot_of_crop.jpg", jpeg_bytes(screenshot_of_crop(original), 75),
        "Check after file 1, with CLIP on and date 2026-12-30. Expect: looks like media filed with a different story.")
    try:
        _video(folder / "7_video.mp4", [other, original, scene(3)])
        made.append((folder / "7_video.mp4", "Check after file 1. Expect: it shares a frame with the photo."))
    except (OSError, subprocess.SubprocessError):
        made.append((folder / "7_video.mp4", "Not created: ffmpeg is not installed."))
    return made
