"""Runs each analyzer in isolation: one failure never hides the other results."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from mediatrace import clip, contradictions, fingerprint, forensics, metadata, provenance, video, visual
from mediatrace.fingerprint import Fingerprint
from mediatrace.models import Claim, Evidence, MediaTraceError, Result
from mediatrace.vault import ORIGINAL, Record, Vault

log = logging.getLogger(__name__)

# The independent sub-models. Add one: write analyze(evidence) -> Result, list it here.
ANALYZERS: dict[str, dict[str, Callable[[Evidence], Result]]] = {
    "image": {"metadata": metadata.analyze, "provenance": provenance.analyze, "forensics": forensics.analyze},
    "video": {"video": video.analyze, "provenance": provenance.analyze},
}


def _guard(name: str, job: Callable[[], Result]) -> Result:
    try:
        return job()
    except MediaTraceError as exc:
        return Result(name, "error", str(exc))
    except Exception:
        log.exception("analyzer %s failed", name)
        return Result(name, "error", "This check crashed. Details are in the program log.")


def _picture_paths(evidence: Evidence) -> dict[str, Path]:
    if evidence.kind == "image":
        return {ORIGINAL: evidence.path}
    return {path.name: path for path in sorted(evidence.out_dir.glob("frame_*.jpg"))}


@dataclass(frozen=True)
class _Content:
    """What the matchers need, prepared before the vault lock is taken."""

    pictures: visual.Pictures = field(default_factory=dict)
    prints: tuple[Fingerprint, ...] = ()
    vectors: visual.Vectors = field(default_factory=dict)


def _prepare(vault: Vault, evidence: Evidence) -> tuple[_Content, list[Result]]:
    box = {"content": _Content()}

    def prints() -> Result:
        pictures = {name: visual.load_picture(path) for name, path in _picture_paths(evidence).items()}
        made = tuple(item for rgb in pictures.values() if (item := fingerprint.compute(rgb)))
        box["content"] = _Content(pictures, made)
        message = "" if made else "Picture is too plain to fingerprint. Only exact file matches were checked."
        return Result("fingerprints", message=message, facts={"fingerprints": len(made)})

    def vectors() -> Result:
        if not clip.model_path(vault.home).exists():
            return Result("clip", "skipped", "CLIP match is off. To turn it on, run: python -m mediatrace clip")
        made = visual.embed_all(vault, box["content"].pictures)
        box["content"] = replace(box["content"], vectors=made)
        return Result("clip", facts={"clip_pictures": len(made)})

    results = [_guard("fingerprints", prints), _guard("clip", vectors)]
    return box["content"], results


def _match(vault: Vault, evidence: Evidence, content: _Content) -> tuple[Result, list[contradictions.Sighting]]:
    """Exact methods first. CLIP then adds items they missed, or upgrades a weak 'scene' match."""
    matches = vault.exact_matches(list(content.prints), evidence.sha256)
    status, message = "ok", ""
    if content.vectors:
        settled = {key for key, match in matches.items() if match.kind != "scene"}
        try:
            extra = visual.search(vault, content.pictures, content.vectors, settled)
            matches |= {key: match for key, match in extra.items() if match.kind == "similar" or key not in matches}
        except Exception:  # keep the exact matches whatever happens here
            log.exception("CLIP search failed")
            status, message = "error", "CLIP search crashed. Exact matches are still shown."
    sightings = vault.sightings(matches)
    listed = [{"id": s.media_id, "name": s.name, "how": s.how} for s in sightings]
    return Result("vault match", status, message, facts={"matches": listed}), sightings


def run(vault: Vault, source: Path, name: str, claim: Claim, case_name: str = "") -> Record:
    media_id, evidence = vault.intake(source, name)
    results = [_guard(key, lambda job=job: job(evidence)) for key, job in ANALYZERS[evidence.kind].items()]
    facts = {key: value for result in results for key, value in result.facts.items()}
    content, prepared = _prepare(vault, evidence)
    box: dict = {"sightings": []}

    def match() -> Result:
        result, box["sightings"] = _match(vault, evidence, content)
        return result

    # Match and save as one step, or two uploads at once would each miss the other.
    with vault.match_lock:
        matched = _guard("vault match", match)
        checked = _guard("claim check", lambda: contradictions.analyze(
            claim, facts, facts.get("ai_generated", False), box["sightings"]))
        vault.save(media_id, case_name.strip()[:100] or "Unsorted", evidence, claim,
                   [checked, *results, *prepared, matched], list(content.prints), content.vectors)
    return vault.get(media_id)


def bottom_line(record: Record) -> tuple[str, str]:
    """Return (level, sentence). Never says 'real' or 'fake'."""
    conflicts, warnings = record.count("contradiction"), record.count("warning")
    failed = sum(result["status"] == "error" for result in record.results)
    tail = f" {failed} check(s) could not run." if failed else ""
    if conflicts:
        return "contradiction", f"The evidence conflicts with the claim in {conflicts} place{'s' * (conflicts > 1)}." + tail
    if warnings:
        return "warning", f"{warnings} thing{'s' * (warnings > 1)} to look at by eye before you trust this." + tail
    return "info", "No conflict found. That does not prove the media or the claim is true." + tail
