"""Optional CLIP search: finds hard crops, filters and screenshots that hashes miss.

CLIP sees meaning, not identity: two beaches score alike. So it only SUGGESTS
candidates. Geometry (matching points in one consistent layout) must CONFIRM them.
"""

import hashlib
import http.client
import threading
import urllib.request
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from mediatrace.models import MediaTraceError

# OpenAI CLIP ViT-B/32 image encoder, MIT licence, 8-bit ONNX export. Pinned to one commit.
MODEL_URL = ("https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/"
             "6b7c523703ae26e39be4b03774966f8571c7f523/onnx/vision_model_quantized.onnx")
MODEL_SHA256 = "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"
MODEL_BYTES = 89_117_001
MODEL_FILE = "clip-vit-base-patch32-q8.onnx"

INPUT, DIMENSIONS = 224, 512
MEAN = np.float32([0.48145466, 0.4578275, 0.40821073])
SPREAD = np.float32([0.26862954, 0.26130258, 0.27577711])
IMAGE_VIEWS, FRAME_VIEWS = 6, 2  # whole, centre square, then four overlapping corners

CANDIDATES = 5
SUGGEST = 0.80    # worth a geometry check
LOOKALIKE = 0.92  # worth showing even when geometry finds nothing
CONFIRM_SIDE = 800
CONFIRM_POINTS = 15
CONFIRM_SHARE = 0.25    # of the candidate point pairs that must agree
CELL = 40               # pixels; side of the tiles compared after lining the pictures up
CELL_MATCH = 0.5        # correlation at which a tile agrees
CELL_DETAIL = 4         # brightness spread below which a tile is too plain to judge
CELL_FLAT = 0.5         # page margins and black bars: they hide the other picture, so they are not a mismatch
MIN_CELLS = 6
CONFIRM_AGREEMENT = 0.55  # of the overlapping tiles that must agree
POINT_RATIO = 0.75
ZOOM = (0.15, 7)

_lock = threading.Lock()


def model_path(home: Path) -> Path:
    return home / "models" / MODEL_FILE


def install(home: Path) -> bool:
    """Download the model once. This is the only network request MediaTrace itself makes."""
    target = model_path(home)
    if target.exists():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f".{uuid.uuid4().hex}.part")
    digest, received = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=60) as source, partial.open("wb") as out:
            while chunk := source.read(1024 * 1024):
                received += len(chunk)
                if received > MODEL_BYTES:
                    raise MediaTraceError("Model download is larger than expected. Nothing was installed.")
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != MODEL_SHA256:
            raise MediaTraceError("Model download does not match its known hash. Nothing was installed.")
        try:
            partial.replace(target)
        except OSError:  # another process installed the same file a moment earlier and has it open
            if not target.exists():
                raise
    except (OSError, http.client.HTTPException) as exc:
        raise MediaTraceError(f"Could not download the model: {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
    return True


@lru_cache(maxsize=1)
def _load(path: Path):
    try:
        import onnxruntime
    except ImportError as exc:
        raise MediaTraceError("CLIP needs onnxruntime. Run: pip install -r requirements.txt") from exc
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise MediaTraceError(f"The CLIP model file was changed. Delete {path} and run: python -m mediatrace clip")
    onnxruntime.disable_telemetry_events()
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 4
    return onnxruntime.InferenceSession(data, options, providers=["CPUExecutionProvider"])


def _centre_square(rgb: np.ndarray) -> np.ndarray:
    height, width = rgb.shape[:2]
    side = min(height, width)
    top, left = (height - side) // 2, (width - side) // 2
    return rgb[top:top + side, left:left + side]


def _views(rgb: np.ndarray, count: int) -> list[np.ndarray]:
    height, width = rgb.shape[:2]
    tall, wide = max(1, height * 6 // 10), max(1, width * 6 // 10)
    corners = [_centre_square(rgb[y:y + tall, x:x + wide]) for y in (0, height - tall) for x in (0, width - wide)]
    return [rgb, _centre_square(rgb), *corners][:count]


def embed(rgb: np.ndarray, home: Path, count: int = IMAGE_VIEWS) -> np.ndarray:
    """Return unit vectors, one per view."""
    with _lock:
        session = _load(model_path(home))
    name = session.get_inputs()[0].name
    vectors = []
    for view in _views(rgb, count):
        small = np.asarray(Image.fromarray(view).resize((INPUT, INPUT), Image.Resampling.BICUBIC), np.float32) / 255
        # One at a time: 8-bit models scale by the whole batch, so batching would change results.
        vectors.append(session.run(None, {name: ((small - MEAN) / SPREAD).transpose(2, 0, 1)[None]})[0][0])
    stacked = np.stack(vectors)
    return stacked / np.linalg.norm(stacked, axis=1, keepdims=True)


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float((a @ b.T).max())
