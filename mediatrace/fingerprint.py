"""Content fingerprints: find the same picture after resizing, recompression, flipping or cropping."""

from dataclasses import dataclass

import cv2
import numpy as np

HASH_LIMIT = 8       # of 64 bits
THUMB = 64
CELL = 4             # thumbnails are compared in 16 x 16 cells
COPY_LIMIT = 0.45    # largest cell difference, in standard deviations, for a true copy
ORB_FEATURES = 400
ORB_RATIO = 0.75
ORB_MIN_INLIERS = 18
SIDE = 640


@dataclass(frozen=True)
class Match:
    """kind: one of RANK. Only identical (same bytes) and copy mean 'same media'."""

    kind: str
    text: str


RANK = ("identical", "copy", "similar", "scene", "lookalike")


@dataclass(frozen=True)
class Fingerprint:
    phash: int
    mirror: int
    points: bytes       # float32 N x 2
    descriptors: bytes  # uint8 N x 32
    thumb: bytes = b""   # uint8 64 x 64


def phash(grey: np.ndarray) -> int:
    small = cv2.resize(grey, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(small)[:8, :8].ravel()
    bits = low > np.median(low[1:])
    return int("".join("1" if bit else "0" for bit in bits), 2)


def compute(rgb: np.ndarray) -> Fingerprint | None:
    """None for flat pictures (black frames, plain colour): they would match everything."""
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    if float(grey.std()) < 6:
        return None
    thumb = cv2.resize(grey, (THUMB, THUMB), interpolation=cv2.INTER_AREA)
    scale = SIDE / max(grey.shape)
    if scale < 1:
        grey = cv2.resize(grey, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    points, descriptors = cv2.ORB_create(nfeatures=ORB_FEATURES).detectAndCompute(grey, None)
    if descriptors is None:
        points, descriptors = (), np.empty((0, 32), np.uint8)
    places = np.float32([p.pt for p in points]).reshape(-1, 2)
    return Fingerprint(phash(grey), phash(cv2.flip(grey, 1)), places.tobytes(), descriptors.tobytes(), thumb.tobytes())
