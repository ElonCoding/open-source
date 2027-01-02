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


def _c2pa_ai(manifest: dict[str, Any]) -> str:
    """'full' only if the file was CREATED by AI; an AI step in later edits is 'part'."""
    actions = [action for item in manifest.get("assertions", []) if str(item.get("label", "")).startswith("c2pa.actions")
               for action in (item.get("data") or {}).get("actions", [])]
    if any(a.get("action") == "c2pa.created" and FULL_AI.search(str(a.get("digitalSourceType", ""))) for a in actions):
        return "full"
    text = json.dumps(manifest)
    return "part" if FULL_AI.search(text) or PART_AI.search(text) else ""


def read_c2pa(evidence: Evidence) -> dict[str, Any] | None:
    """Validate Content Credentials offline. None means no manifest was found."""
    import c2pa  # native library: a load failure must only disable this analyzer

    mime = MIME.get(evidence.fmt)
    if mime is None:
        return None
    with c2pa.Settings.from_dict(C2PA_SETTINGS) as settings, c2pa.Context(settings) as context:
        with evidence.path.open("rb") as stream:
            reader = c2pa.Reader.try_create(mime, stream, context=context)
            if reader is None:
                return None
            with reader:
                store = json.loads(reader.json())
    active = store.get("manifests", {}).get(store.get("active_manifest"), {})
    signature = active.get("signature_info") or {}
    failures = [clean(item.get("code", "")) for item in store.get("validation_status") or []]
    return {"state": clean(store.get("validation_state", "unknown")), "issues": failures,
            "signer": clean(signature.get("issuer", "")), "signed_at": clean(signature.get("time", "")),
            "generator": clean(active.get("claim_generator") or active.get("claim_generator_info", "")),
            "ai": _c2pa_ai(active)}


def _c2pa_findings(info: dict[str, Any]) -> list[Finding]:
    signer = info["signer"] or "unknown signer"
    if info["state"].lower() == "invalid":
        found = [Finding("warning", "Content Credentials fail validation", f"{signer}: {', '.join(info['issues'])}",
                         "The file may have changed after signing. Some editors also break credentials by accident.")]
    else:
        trusted = info["state"].lower() == "trusted"
        found = [Finding("notice", "Content Credentials present and intact", f"Signed by {signer}.",
                         "Shows who signed and that the file is unchanged since. It does not show the scene is true."
                         + ("" if trusted else " The signer was not checked against a trust list."))]
    if info["ai"]:
        found.append(Finding("warning", "Credentials say AI was used", "The manifest declares an AI source type.",
                             "May mean fully generated or only partly edited with AI."))
    return found


def _label_bytes(evidence: Evidence) -> bytes:
    """Whole image, or just the two ends of a video, where its labels are kept."""
    if evidence.kind == "image" or evidence.size <= 2 * SCAN_BYTES:
        return evidence.path.read_bytes()
    with evidence.path.open("rb") as handle:
        head = handle.read(SCAN_BYTES)
        handle.seek(-SCAN_BYTES, 2)
        return head + handle.read()


def analyze(evidence: Evidence) -> Result:
    data = _label_bytes(evidence)
    full, hints = ai_markers(evidence, data)
    facts: dict[str, Any] = {"ai_markers": full + hints}
    findings = []
    if full:
        findings.append(Finding("warning", "File is labelled as AI-made", "; ".join(full), FORGEABLE))
    if hints:
        findings.append(Finding("warning", "File carries a hint of AI use", "; ".join(hints), "May be a small edit. " + FORGEABLE))
    try:
        info = read_c2pa(evidence)
    except Exception as exc:  # native parser on hostile input; report it, keep the other results
        info = None
        facts["c2pa_error"] = clean(exc, 200)
    facts["ai_generated"] = bool(full) or bool(info and info["ai"] == "full")
    if info:
        facts["c2pa"] = info
        findings += _c2pa_findings(info)
    elif has_c2pa(data):
        findings.append(Finding("notice", "Content Credentials found but not readable",
                                facts.get("c2pa_error", "The manifest could not be parsed."),
                                "Check the file with another Content Credentials reader."))
    if not findings:
        findings.append(Finding("info", "No origin labels found", "No Content Credentials or AI markers.",
                                "Most real photos and most AI pictures online have none. This says nothing either way."))
    return Result("provenance", findings=tuple(findings), facts=facts)
