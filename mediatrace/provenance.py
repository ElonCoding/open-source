"""Where does the file say it came from? C2PA credentials and AI-generator markers."""

import json
import re
from typing import Any

from PIL import Image

from mediatrace.containers import has_c2pa
from mediatrace.metadata import EXIF_IFD, clean, read_xmp
from mediatrace.models import Evidence, Finding, Result

FULL_AI = re.compile(r"digitalsourcetype/(trainedAlgorithmicMedia|trainedAlgorithmicData)", re.I)
PART_AI = re.compile(r"digitalsourcetype/compositeWithTrainedAlgorithmicMedia", re.I)
GENERATORS = ("midjourney", "dall-e", "dall·e", "stable diffusion", "novelai", "comfyui", "adobe firefly",
              "invokeai", "flux.1", "ideogram", "leonardo.ai")
USER_COMMENT, SOFTWARE = 0x9286, 0x0131
SCAN_BYTES = 8 * 1024 * 1024
MIME = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "tif": "image/tiff", "gif": "image/gif",
        "mp4": "video/mp4", "mov": "video/quicktime", "avi": "video/avi"}
# Local-first: reading a file must never make a network request. Identity assertions
# are off because resolving one contacts a host named inside the (hostile) file.
C2PA_SETTINGS = {"verify": {"remote_manifest_fetch": False, "ocsp_fetch": False},
                 "core": {"decode_identity_assertions": False, "allowed_network_hosts": []}}
FORGEABLE = "Anyone can add or remove this label. Strong hint, not proof."


def _decode_comment(raw: Any) -> str:
    if not isinstance(raw, bytes):
        return clean(raw)
    prefix, body = raw[:8], raw[8:]
    if prefix.startswith(b"UNICODE"):
        # The byte order is not recorded; the one giving more ASCII is right.
        return max((clean(body.decode(codec, "ignore")) for codec in ("utf-16-be", "utf-16-le")),
                   key=lambda text: sum(c.isascii() for c in text))
    return clean(body)


def ai_markers(evidence: Evidence, data: bytes) -> tuple[list[str], list[str]]:
    """Return (labels saying the whole file is AI-made, weaker AI hints)."""
    xmp = read_xmp(data)
    full = ["XMP digital source type: fully AI-generated"] if FULL_AI.search(xmp) else []
    hints = ["XMP digital source type: partly AI-edited"] if PART_AI.search(xmp) else []
    if evidence.kind != "image":
        return full, hints
    with Image.open(evidence.path) as image:
        exif = image.getexif()
        text = {str(k).lower(): v for k, v in image.info.items() if isinstance(v, (str, bytes)) and k not in {"exif", "icc_profile"}}
        comment = _decode_comment(exif.get_ifd(EXIF_IFD).get(USER_COMMENT, b""))
        software = clean(exif.get(SOFTWARE, ""))
    settings = clean(text.get("parameters", "")) or comment
    if "Steps:" in settings and ("Sampler" in settings or "Seed" in settings):
        full.append(f"Stable Diffusion settings: {settings[:160]}")
    if "class_type" in str(text.get("prompt", "")):
        full.append("ComfyUI workflow graph")
    # Only fields naming the creating program. A caption may mention an AI tool in passing.
    joined = " ".join([software, *(clean(text.get(key, "")) for key in ("software", "source"))]).lower()
    hints += [f"AI program named as the software: {name}" for name in GENERATORS if name in joined]
    return full, hints
