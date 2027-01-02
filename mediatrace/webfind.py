"""Optional: let Google Vision list pages that hold the same picture. Needs the user's own key."""

import base64
import io
import json
import os
import urllib.request

from PIL import Image, ImageOps

from mediatrace.models import MediaTraceError
from mediatrace.vault import Record, Vault

KEY_NAME = "MEDIATRACE_VISION_KEY"
ADDRESS = "https://vision.googleapis.com/v1/images:annotate"
SENT_SIDE = 1600
MAX_PAGES = 8
TIMEOUT = 30
ANSWER_BYTES = 5_000_000


def ready() -> bool:
    return bool(os.environ.get(KEY_NAME))


def find_pages(vault: Vault, record: Record) -> list[str]:
    """Send a resized copy, without metadata, and return page addresses."""
    key = os.environ.get(KEY_NAME, "")
    if not key:
        raise MediaTraceError(f"Automatic search is off. Set {KEY_NAME} to your Google Vision key.", "page")
    path = vault.picture_path(record.id, record.picture_names[0]) if record.picture_names else None
    if not path:
        raise MediaTraceError("The stored picture is missing.", "page")
    with Image.open(path) as image:
        small = ImageOps.exif_transpose(image).convert("RGB")
    small.thumbnail((SENT_SIDE, SENT_SIDE))
    clean = Image.new("RGB", small.size)
    clean.paste(small)
    buffer = io.BytesIO()
    clean.save(buffer, "JPEG", quality=88)
    body = {"requests": [{"image": {"content": base64.b64encode(buffer.getvalue()).decode()},
                          "features": [{"type": "WEB_DETECTION", "maxResults": 30}]}]}
    call = urllib.request.Request(ADDRESS, json.dumps(body).encode(),
                                  {"Content-Type": "application/json", "X-Goog-Api-Key": key})
    vault.log("web search", {"media": record.id, "sent_to": "vision.googleapis.com"})
    try:
        with urllib.request.urlopen(call, timeout=TIMEOUT) as reply:
            answer = json.loads(reply.read(ANSWER_BYTES))["responses"][0]
    except (OSError, ValueError, KeyError, IndexError) as exc:
        raise MediaTraceError("Google Vision did not accept the search. Check the key and your connection.", "page") from exc
    if "error" in answer:
        raise MediaTraceError("Google Vision could not search this picture.", "page")
    pages = [page.get("url", "") for page in answer.get("webDetection", {}).get("pagesWithMatchingImages", [])]
    return list(dict.fromkeys(url for url in pages if url.startswith("http")))[:MAX_PAGES]
