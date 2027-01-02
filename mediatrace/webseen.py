"""When was this picture first online? Reads a page, confirms the picture is on it, then dates it.

A date alone is not enough. The picture must be found on the page by pixels, or the page proves nothing.
"""

import io
import json
import logging
import re
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import cv2
import numpy as np
from PIL import Image, ImageOps

from mediatrace import clip, fetch, fingerprint, webdates
from mediatrace.contradictions import WebCopy, check_web
from mediatrace.metadata import clean
from mediatrace.models import MediaTraceError, Result
from mediatrace.summary import claim_of
from mediatrace.vault import Record, Vault
from mediatrace.visual import load_picture

log = logging.getLogger(__name__)
ARCHIVE = "https://web.archive.org"
SERVED = re.compile(r"^https?://web\.archive\.org/web/(\d{14})")
MAX_PICTURES = 16
MAX_FRAMES = 8
MIN_SIDE = 120
MAX_PIXELS = 40_000_000
WORK_SIDE = 1600  # enough for matching, and keeps hostile pages from filling the memory
SAVED_SIDE = 1000
DOWNLOADS = 4


@dataclass(frozen=True)
class Found:
    url: str
    rgb: np.ndarray
    kind: str  # copy | similar
    points: int = 0


class _Own:
    """The checked picture, or a few frames of the checked video, prepared once."""

    def __init__(self, pictures: list[np.ndarray]) -> None:
        self.prints = [made for rgb in pictures if (made := fingerprint.compute(rgb))]
        self.features = [(clip.features(rgb), clip.features(rgb[:, ::-1].copy())) for rgb in pictures]

    def match(self, url: str, rgb: np.ndarray) -> Found | None:
        other = fingerprint.compute(rgb)
        if other and any((hit := fingerprint.compare(own, other)) and hit.kind == "copy" for own in self.prints):
            return Found(url, rgb, "copy")
        target = clip.features(rgb)
        points = max((clip.agreeing(straight, target) or clip.agreeing(flipped, target)
                      for straight, flipped in self.features), default=0)
        return Found(url, rgb, "similar", points) if points else None


def _own_pictures(vault: Vault, record: Record) -> _Own:
    names = record.picture_names
    step = max(1, len(names) / MAX_FRAMES)
    picked = names if len(names) <= MAX_FRAMES else [names[int(i * step)] for i in range(MAX_FRAMES)]
    paths = [path for name in picked if (path := vault.picture_path(record.id, name))]
    if not paths:
        raise MediaTraceError("The stored picture is missing, so nothing can be compared.", "page")
    return _Own([load_picture(path) for path in paths])


def _decode(body: bytes) -> np.ndarray | None:
    try:
        with Image.open(io.BytesIO(body), formats=("JPEG", "PNG", "WEBP", "GIF", "AVIF")) as image:
            if min(image.size) < MIN_SIDE or image.width * image.height > MAX_PIXELS:
                return None
            image.draft("RGB", (WORK_SIDE, WORK_SIDE))
            small = ImageOps.exif_transpose(image).convert("RGB")
            small.thumbnail((WORK_SIDE, WORK_SIDE))
            return np.asarray(small)
    except (OSError, ValueError, MemoryError, SyntaxError, Image.DecompressionBombError):
        return None


def _download(url: str) -> tuple[str, np.ndarray | None]:
    try:
        return url, _decode(fetch.get(url, fetch.PICTURE_BYTES).body)
    except MediaTraceError:
        return url, None


def _pictures(urls: tuple[str, ...]) -> Iterator[tuple[str, np.ndarray]]:
    with ThreadPoolExecutor(DOWNLOADS) as pool:
        for start in range(0, min(len(urls), MAX_PICTURES), DOWNLOADS):  # small batches: a match ends the work early
            for url, rgb in pool.map(_download, urls[start:min(start + DOWNLOADS, MAX_PICTURES)]):
                if rgb is not None:
                    yield url, rgb


def _best(own: _Own, urls: tuple[str, ...]) -> tuple[Found | None, int]:
    """Return the best match and how many pictures could be read."""
    found, read = None, 0
    for url, rgb in _pictures(urls):
        try:
            hit = own.match(url, rgb)
        except (cv2.error, MemoryError):  # one odd or huge picture must not end the check
            log.exception("could not compare %s", url)
            continue
        read += 1
        if hit and hit.kind == "copy":
            return hit, read
        found = max(filter(None, (found, hit)), key=lambda item: item.points, default=None)
    return found, read


def _first_capture(url: str) -> str | None:
    """Time stamp of the oldest copy that archive.org holds of this exact address."""
    query = f"{ARCHIVE}/cdx/search/cdx?url={quote(url, safe='')}&limit=1&output=json&fl=timestamp&filter=statuscode:200"
    rows = json.loads(fetch.get(query).body or b"[]")
    stamp = rows[1][0] if len(rows) > 1 else ""
    return stamp if len(stamp) == 14 and stamp.isdigit() else None


def _file_name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()


def _saved_copy(own: _Own, stamp: str, picture_url: str, found: Found) -> tuple[str, str] | None:
    """Compare the pixels of the archived picture. The same address may have held another picture before."""
    try:
        answer = fetch.get(f"{ARCHIVE}/web/{stamp}id_/{picture_url}", fetch.PICTURE_BYTES)
    except MediaTraceError:
        return None
    # archive.org redirects to the nearest capture, which can be years later. Use the date it really served.
    served = SERVED.search(answer.url)
    old = _decode(answer.body)
    hit = own.match(picture_url, old) if old is not None and served else None
    return (served[1], picture_url) if hit and (hit.kind == "copy" or found.kind != "copy") else None


def _archived_picture(own: _Own, _page_url: str, found: Found) -> tuple[str, str] | None:
    stamp = _first_capture(found.url)
    return _saved_copy(own, stamp, found.url, found) if stamp else None


def _archived_page(own: _Own, page_url: str, found: Found) -> tuple[str, str] | None:
    """The picture may have moved. Look for a file of the same name on the oldest saved page."""
    stamp = _first_capture(page_url) if page_url != found.url else None
    if not stamp:
        return None
    old = fetch.get(f"{ARCHIVE}/web/{stamp}id_/{page_url}").body.decode("utf-8", "replace")
    page, name = webdates.read_page(old, page_url), _file_name(found.url)
    same_name = [url for url in (*page.lead, *page.pictures) if _file_name(url) == name and url != found.url]
    return _saved_copy(own, stamp, same_name[0], found) if name and same_name else None


def _archived(own: _Own, page_url: str, found: Found) -> tuple[datetime, str] | None:
    """Oldest archive.org date that provably shows this picture, with the address that proves it."""
    dated, failures = [], []
    for step in (_archived_picture, _archived_page):
        try:
            if hit := step(own, page_url, found):
                dated.append(hit)
        except (MediaTraceError, ValueError, IndexError) as exc:  # one failed lookup must not hide the other
            failures.append(exc)
    if not dated:
        if failures:
            raise failures[0]
        return None
    stamp, address = min(dated)
    return datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc), f"{ARCHIVE}/web/{stamp}/{address}"


def look(own: _Own, url: str) -> tuple[WebCopy, Found | None, list[str]]:
    """Return what the page shows, the matching picture, and notes on steps that failed."""
    notes: list[str] = []
    video, posted = webdates.youtube_id(url), webdates.post_time(url)
    title, published, lead, pictures = "", None, (), ()
    try:
        answer = fetch.get(f"https://www.youtube.com/watch?v={video}" if video else url)
    except MediaTraceError as exc:
        if not (posted or video):
            raise
        notes.append(str(exc))
    else:
        if answer.kind.startswith("image/"):
            lead = (answer.url,)
        else:
            page = webdates.read_page(answer.body.decode("utf-8", "replace"), answer.url)
            title, published, lead, pictures = page.title, page.published, page.lead, page.pictures
    found, read = _best(own, webdates.youtube_pictures(video) if video else (*lead, *pictures))
    if not read:
        notes.append("No picture on that page could be read. Some sites need a login or a script.")
    # An uploader can swap the cover of an old video. Only frames cut from the video itself share its date.
    own_frame = found is None or _file_name(found.url).removesuffix(".jpg") in webdates.YOUTUBE_CUTS
    platform = posted or (published if video and own_frame else None)
    dates = [(platform, "platform", url)] if platform else []
    if published and not platform:
        dates.append((published, "page", url))
    if found and not video:
        try:
            if archived := _archived(own, url, found):
                dates.append((archived[0], "archive", archived[1]))
        except (MediaTraceError, ValueError, IndexError) as exc:
            log.info("archive.org lookup failed: %s", exc)
            notes.append("archive.org did not answer, so its date is missing. Try again later.")
    copy = WebCopy(url, title or urlsplit(url).hostname or url, found.kind if found else "", found.points if found else 0,
                   bool(read), tuple((when.isoformat(), basis, proof) for when, basis, proof in dates))
    return copy, found, notes


def check(vault: Vault, record: Record, url: str, seen_by_eye: bool = False) -> Result:
    """Check one page and file the outcome. `seen_by_eye`: the user opened it and saw the same picture."""
    url = fetch.clean_url(url)
    if any(item["url"] == url and item["kind"] for item in record.web):
        raise MediaTraceError("That page is already filed with this item.", "page")
    copy, found, notes = look(_own_pictures(vault, record), url)
    if not found and seen_by_eye:
        copy, notes = replace(copy, kind="eye"), []
    artifacts: tuple[str, ...] = ()
    if found:
        artifacts = (f"web_{uuid.uuid4().hex[:8]}.jpg",)
        saved = Image.fromarray(found.rgb)
        saved.thumbnail((SAVED_SIDE, SAVED_SIDE))
        saved.save(vault.artifact_dir / record.id / artifacts[0], "JPEG", quality=88)
    facts = {**asdict(copy), "picture": artifacts[0] if artifacts else ""}
    result = Result("web check", message=" ".join(notes), findings=tuple(check_web(claim_of(record), copy)),
                    facts={"web": facts}, artifacts=artifacts)
    vault.add_web_check(record.id, result)
    return result


def download_picture(url: str, target: Path) -> str:
    """Save the picture at an address, or the main picture of a page. Returns a file name for it."""
    answer = fetch.get(url, fetch.PICTURE_BYTES)
    if not answer.kind.startswith("image/"):
        page = webdates.read_page(answer.body.decode("utf-8", "replace"), answer.url)
        if not page.lead:
            raise MediaTraceError("No main picture found there. Save the picture and add it as a file.", "source_url")
        answer = fetch.get(page.lead[0], fetch.PICTURE_BYTES)
    target.write_bytes(answer.body)
    return clean(_file_name(answer.url), 120) or "web picture"
