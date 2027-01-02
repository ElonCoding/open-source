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


def largest_cell_difference(a: bytes, b: bytes, mirror: bool = False) -> float:
    """A hash cannot tell two shots from one fixed camera apart. A local comparison can."""
    if not a or not b:
        return float("inf")

    def normal(raw: bytes) -> np.ndarray:
        values = np.frombuffer(raw, np.uint8).reshape(THUMB, THUMB).astype(np.float32)
        return (values - values.mean()) / max(float(values.std()), 4)

    first = normal(a)[:, ::-1] if mirror else normal(a)
    gap = (first - normal(b)).reshape(THUMB // CELL, CELL, THUMB // CELL, CELL).mean(axis=(1, 3))
    return float(np.abs(gap).max())


def compare(a: Fingerprint, b: Fingerprint) -> Match | None:
    """Explain how two pictures match, or return None."""
    for mirror, own in ((False, a.phash), (True, a.mirror)):
        distance = (own ^ b.phash).bit_count()
        if distance > HASH_LIMIT:
            continue
        side = "mirrored " if mirror else ""
        if largest_cell_difference(a.thumb, b.thumb, mirror) <= COPY_LIMIT:
            return Match("copy", f"{side}copy (hash differs in {distance} of 64 bits)")
        return Match("similar", f"{side}look-alike or edited version (hash differs in {distance} of 64 bits)")
    if inliers := _shared_points(a, b):
        return Match("scene", f"shared scene or crop ({inliers} matching points)")
    return None


def _shared_points(a: Fingerprint, b: Fingerprint) -> int:
    first, second = (np.frombuffer(f.descriptors, np.uint8).reshape(-1, 32) for f in (a, b))
    if min(len(first), len(second)) < ORB_MIN_INLIERS:
        return 0
    places_a, places_b = (np.frombuffer(f.points, np.float32).reshape(-1, 2) for f in (a, b))
    good = [pair[0] for pair in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(first, second, k=2)
            if len(pair) == 2 and pair[0].distance < ORB_RATIO * pair[1].distance]
    if len(good) < ORB_MIN_INLIERS:
        return 0
    matrix, mask = cv2.estimateAffinePartial2D(
        places_a[[m.queryIdx for m in good]], places_b[[m.trainIdx for m in good]],
        method=cv2.RANSAC, ransacReprojThreshold=4)
    if matrix is None:
        return 0
    zoom = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    inliers = int(mask.sum())
    return inliers if inliers >= ORB_MIN_INLIERS and 0.15 < zoom < 7 else 0
