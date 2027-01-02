"""Joins CLIP to the vault: embed pictures, suggest candidates, confirm by geometry."""

import logging
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from mediatrace import clip, fingerprint
from mediatrace.fingerprint import Match
from mediatrace.models import MediaTraceError
from mediatrace.vault import ORIGINAL, Vault

log = logging.getLogger(__name__)
Pictures = dict[str, np.ndarray]
Vectors = dict[str, np.ndarray]
PAIRS_PER_ITEM = 3  # picture pairs tried per earlier item; matters for videos


def load_picture(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(ImageOps.exif_transpose(image).convert("RGB"))


def embed_all(vault: Vault, pictures: Pictures) -> Vectors:
    """Vectors by picture name. Plain pictures are left out: they resemble every other plain one."""
    views = clip.IMAGE_VIEWS if ORIGINAL in pictures else clip.FRAME_VIEWS
    return {name: clip.embed(rgb, vault.home, views) for name, rgb in pictures.items() if fingerprint.compute(rgb)}


def search(vault: Vault, pictures: Pictures, vectors: Vectors, skip: set[str]) -> dict[str, Match]:
    """Find earlier items that share content. `skip` holds items already matched more exactly."""
    pairs: dict[str, list[tuple[float, str, str]]] = {}
    for media_id, stored_name, stored in vault.embeddings():
        if media_id in skip:
            continue
        for name, own in vectors.items():
            if (score := clip.similarity(own, stored)) >= clip.SUGGEST:
                pairs.setdefault(media_id, []).append((score, name, stored_name))
    ranked = {key: sorted(found, reverse=True)[:PAIRS_PER_ITEM] for key, found in pairs.items()}
    closest = sorted(ranked, key=lambda key: ranked[key][0][0], reverse=True)[:clip.CANDIDATES]
    seen = lru_cache(maxsize=None)(lambda name, flip: clip.features(pictures[name][:, ::-1].copy() if flip else pictures[name]))
    matches = {key: _confirm(vault, key, ranked[key], seen) for key in closest}
    return {key: match for key, match in matches.items() if match}


def _confirm(vault: Vault, media_id: str, pairs: list[tuple[float, str, str]], seen: Callable) -> Match | None:
    for _score, name, stored_name in pairs:
        try:
            path = vault.picture_path(media_id, stored_name)
            target = clip.features(load_picture(path)) if path else None
        except Exception:  # a damaged older picture must not stop this search
            log.exception("could not read a stored picture of %s", media_id)
            continue
        if target and (points := clip.agreeing(seen(name, False), target) or clip.agreeing(seen(name, True), target)):
            return Match("similar", f"edited copy, crop or same scene ({points} points line up)")
    best = pairs[0][0]
    return Match("lookalike", f"looks alike only (CLIP {best:.2f}, not confirmed)") if best >= clip.LOOKALIKE else None


def index_missing(vault: Vault) -> tuple[int, list[str]]:
    """Embed items checked before CLIP was installed. Returns (items done, names that failed)."""
    done, failed = 0, []
    for record in vault.without_embeddings():
        try:
            paths = {name: vault.picture_path(record.id, name) for name in record.picture_names}
            if not all(paths.values()):
                failed.append(record.name)
                continue
            vectors = embed_all(vault, {name: load_picture(path) for name, path in paths.items()})
            vault.add_embeddings(record.id, vectors)
            done += bool(vectors)
        except MediaTraceError:
            raise  # a model problem affects every item, so stop
        except Exception:  # one damaged picture must not stop the rest
            log.exception("could not index %s", record.id)
            failed.append(record.name)
    return done, failed
