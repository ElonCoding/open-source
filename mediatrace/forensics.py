"""Pixel forensics. Every signal here has innocent causes, and the wording says so."""

import io
from typing import Any

import cv2
import numpy as np
from PIL import Image

from mediatrace.models import Evidence, Finding, Result

BLOCK = 16
GHOST_STEP = 4
GHOST_QUALITIES = range(40, 97, GHOST_STEP)
GHOST_DIP = 1.35          # how much lower a block's error must be than at neighbouring qualities
GHOST_AREA = (0.01, 0.55)  # share of blocks that counts as "local"
GHOST_MIN_BLOCKS = 12
GHOST_MIN_FILL = 0.5      # solid patch, not scattered noise
MAX_SIDE = 4096
CLONE_SIDE = 1400
CLONE_RATIO = 0.55
CLONE_MIN_INLIERS = 14
CLONE_MIN_SHIFT = 0.04    # of the longer side
PREVIEW_SIDE = 1400

# ITU-T T.81 Annex K luminance table, used by libjpeg and most software.
STANDARD_LUMA = np.array([
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99])


def standard_quality(table: list[int]) -> tuple[int, bool]:
    """Return (closest libjpeg quality, exact match?)."""
    given = np.sort(np.asarray(table))  # order-independent: zigzag or not
    best = (0, float("inf"))
    for quality in range(1, 101):
        scale = 5000 // quality if quality < 50 else 200 - 2 * quality
        expected = np.sort(np.clip((STANDARD_LUMA * scale + 50) // 100, 1, 255))
        error = float(np.abs(expected - given).sum())
        if error < best[1]:
            best = (quality, error)
    return best[0], best[1] == 0


def recompress(rgb: np.ndarray, quality: int) -> np.ndarray:
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, "JPEG", quality=quality, subsampling=0)
    return np.asarray(Image.open(buffer).convert("RGB"))


def block_mean(values: np.ndarray, block: int = BLOCK) -> np.ndarray:
    height, width = (side // block * block for side in values.shape[:2])
    return values[:height, :width].reshape(height // block, block, width // block, block).mean(axis=(1, 3))


def centre_crop(rgb: np.ndarray) -> np.ndarray:
    """Limit work without resampling (which would erase JPEG traces). Keeps the 16 px grid."""
    def span(side: int) -> slice:
        start = max(0, (side - MAX_SIDE) // 2) // BLOCK * BLOCK
        return slice(start, start + MAX_SIDE)
    return rgb[span(rgb.shape[0]), span(rgb.shape[1])]


def ghost_possible(rgb: np.ndarray, saved_quality: int) -> bool:
    return saved_quality >= GHOST_QUALITIES[3] + GHOST_STEP and min(rgb.shape[:2]) >= BLOCK * 8


def ghost_scan(rgb: np.ndarray, saved_quality: int) -> dict[str, Any] | None:
    """Farid's JPEG ghost: a region once saved at lower quality Q shows an error dip at Q."""
    qualities = [q for q in GHOST_QUALITIES if q <= saved_quality]
    if not ghost_possible(rgb, saved_quality):
        return None
    source = rgb.astype(np.float32)
    errors = np.stack([block_mean(((source - recompress(rgb, q)) ** 2).mean(axis=2)) for q in qualities])
    textured = block_mean(source.mean(axis=2) ** 2) - block_mean(source.mean(axis=2)) ** 2 > 20
    best = None
    for index in range(1, len(qualities) - 1):
        if qualities[index] > saved_quality - 2 * GHOST_STEP:
            break  # dips near the final quality come from the final save itself
        around = (errors[index - 1] + errors[index + 1]) / 2
        dips = ((around / (errors[index] + 1e-3) > GHOST_DIP) & textured).astype(np.uint8)
        region = _largest_region(dips)
        if region and (best is None or region["blocks"] > best["blocks"]):
            best = {**region, "quality": qualities[index]}
    return best


def _largest_region(mask: np.ndarray) -> dict[str, Any] | None:
    joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    joined = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=4)
    if count < 2:
        return None
    x, y, width, height, area = (int(v) for v in stats[1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))])
    share = area / mask.size
    if area < GHOST_MIN_BLOCKS or area / (width * height) < GHOST_MIN_FILL or not GHOST_AREA[0] <= share <= GHOST_AREA[1]:
        return None
    return {"box": [x * BLOCK, y * BLOCK, width * BLOCK, height * BLOCK], "blocks": area, "share": round(share, 3)}


def find_clones(rgb: np.ndarray) -> dict[str, Any] | None:
    """Copy-move: match the image against itself and look for one consistent shift."""
    scale = min(1.0, CLONE_SIDE / max(rgb.shape[:2]))
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    if scale < 1:
        grey = cv2.resize(grey, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    points, descriptors = cv2.SIFT_create(nfeatures=3000).detectAndCompute(grey, None)
    if descriptors is None or len(points) < CLONE_MIN_INLIERS * 2:
        return None
    minimum = CLONE_MIN_SHIFT * max(grey.shape)
    pairs = set()
    for matches in cv2.BFMatcher(cv2.NORM_L2).knnMatch(descriptors, descriptors, k=6):
        others = [m for m in matches if m.trainIdx != m.queryIdx and
                  np.hypot(*np.subtract(points[m.queryIdx].pt, points[m.trainIdx].pt)) > minimum]
        # A ratio test against the next-best match rejects repeating patterns such as windows.
        if len(others) >= 2 and others[0].distance < CLONE_RATIO * others[1].distance:
            a, b = points[others[0].queryIdx].pt, points[others[0].trainIdx].pt
            pairs.add((min(a, b), max(a, b)))
    if len(pairs) < CLONE_MIN_INLIERS:
        return None
    ordered = sorted(pairs)
    source, target = (np.float32([pair[side] for pair in ordered]) for side in (0, 1))
    matrix, inliers = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC, ransacReprojThreshold=3)
    if matrix is None or int(inliers.sum()) < CLONE_MIN_INLIERS:
        return None
    zoom = float(np.hypot(matrix[0, 0], matrix[1, 0]))
    if not 0.5 < zoom < 2:
        return None
    keep = inliers.ravel().astype(bool)
    return {"points": int(keep.sum()), "source": (source[keep] / scale).tolist(), "target": (target[keep] / scale).tolist()}


def _save_preview(rgb: np.ndarray, path) -> None:
    picture = Image.fromarray(rgb)
    picture.thumbnail((PREVIEW_SIDE, PREVIEW_SIDE))
    picture.save(path)


def ela_picture(rgb: np.ndarray) -> np.ndarray:
    difference = np.abs(rgb.astype(np.int16) - recompress(rgb, 90)).astype(np.float32)
    return np.clip(difference * 255 / max(float(np.percentile(difference, 99.5)), 8), 0, 255).astype(np.uint8)


def noise_picture(rgb: np.ndarray) -> np.ndarray:
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    residual = np.abs(grey.astype(np.float32) - cv2.medianBlur(grey, 3))
    smooth = cv2.blur(residual, (BLOCK, BLOCK))
    scaled = np.clip(smooth * 255 / max(float(np.percentile(smooth, 99)), 1), 0, 255).astype(np.uint8)
    return cv2.cvtColor(cv2.applyColorMap(scaled, cv2.COLORMAP_VIRIDIS), cv2.COLOR_BGR2RGB)


def analyze(evidence: Evidence) -> Result:
    with Image.open(evidence.path) as image:
        tables = getattr(image, "quantization", None) if image.format == "JPEG" else None
        animated = getattr(image, "n_frames", 1) > 1 and image.format != "TIFF"
        rgb = np.asarray(image.convert("RGB"))
    full = rgb
    rgb = centre_crop(rgb)
    facts: dict[str, Any] = {}
    findings = []
    if rgb.shape != full.shape:
        facts["analysed_area"] = f"centre {rgb.shape[1]} x {rgb.shape[0]}"
    if animated:
        facts["frames"] = "first frame only"

    quality = 100
    if tables and 0 in tables:
        quality, exact = standard_quality(tables[0])
        facts["jpeg_quality"] = f"about {quality}" + ("" if exact else " (custom table: camera maker or Adobe)")
    low_quality = bool(tables) and quality < 60
    if low_quality:
        findings.append(Finding("info", "Heavily compressed: pixel tests are weak here", f"JPEG quality about {quality}.",
                                "Strong compression erases editing traces. Find an earlier, better copy."))

    marked = full.copy()
    thickness = max(2, max(full.shape) // 400)
    ghost = ghost_scan(rgb, quality)
    if ghost:
        facts["ghost"] = ghost
        offset_y, offset_x = ((a - b) // 2 // BLOCK * BLOCK for a, b in zip(full.shape[:2], rgb.shape[:2]))
        x, y, w, h = ghost["box"]
        cv2.rectangle(marked, (x + offset_x, y + offset_y), (x + offset_x + w, y + offset_y + h), (255, 64, 32), thickness)
        findings.append(Finding("warning", "One area has a different save history",
                                f"About {ghost['share']:.0%} of the picture looks saved before at quality near {ghost['quality']}. The rest does not.",
                                "Pasted content does this. Stickers, logos and smooth texture sometimes do too. Look at the marked box."))
    clones = find_clones(full)
    if clones:
        facts["clone_points"] = clones["points"]
        for a, b in zip(clones["source"], clones["target"]):
            cv2.line(marked, tuple(map(round, a)), tuple(map(round, b)), (255, 210, 0), thickness)
        findings.append(Finding("warning", "Same detail appears twice", f"{clones['points']} points match a second place in the picture.",
                                "Copy-paste does this. So do repeated signs, tiles and mirrors. Look at the yellow lines."))
    if not ghost_possible(rgb, quality):
        findings.append(Finding("info", "JPEG ghost test was not run", "The picture is too small or too compressed for it."))
    if not ghost and not clones:
        findings.append(Finding("info", "No pixel edit signals found", "The pixel tests that ran found nothing.",
                                "These tests miss most edits, above all in smooth areas. This does not show the picture is real."))

    artifacts = {"ela.png": ela_picture(rgb), "noise.png": noise_picture(rgb)}
    if ghost or clones:
        artifacts["marked.png"] = marked
    for name, picture in artifacts.items():
        _save_preview(picture, evidence.out_dir / name)
    return Result("forensics", findings=tuple(findings), facts=facts, artifacts=tuple(artifacts))
