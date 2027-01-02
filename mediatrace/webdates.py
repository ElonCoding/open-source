"""Reads dates and pictures out of web pages and post addresses."""

import base64
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from mediatrace.metadata import clean

X_EPOCH_MS = 1288834974657
INSTAGRAM_EPOCH_MS = 1314220021721
DATE_META = {"article:published_time", "og:published_time", "datepublished", "uploaddate", "date", "pubdate",
             "publishdate", "publish-date", "dc.date.issued", "parsely-pub-date", "sailthru.date"}
PICTURE_META = {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}
YOUTUBE_ID = re.compile(r"^[\w-]{11}$")
YOUTUBE_CUTS = ("hq1", "hq2", "hq3")  # cut from the video itself; the cover picture can be replaced
YOUTUBE_FRAMES = (*YOUTUBE_CUTS, "maxresdefault", "hqdefault")
MAX_LISTED = 300
OLDEST = datetime(1995, 1, 1)


@dataclass(frozen=True)
class WebPage:
    title: str
    published: datetime | None
    lead: tuple[str, ...]      # pictures the page names as its own
    pictures: tuple[str, ...]  # every other picture on it


def _from_ms(value: int) -> datetime | None:
    try:
        made = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
    except OverflowError:
        return None
    return made if datetime(2010, 1, 1, tzinfo=timezone.utc) < made < datetime.now(timezone.utc) + timedelta(days=1) else None


def post_time(url: str) -> datetime | None:
    """X, TikTok and Instagram put the posting time inside the post number. The poster cannot change it."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("mobile.").removeprefix("m.")
    if host in {"x.com", "twitter.com"} and (match := re.search(r"/status(?:es)?/(\d{15,20})", parts.path)):
        return _from_ms((int(match[1]) >> 22) + X_EPOCH_MS)
    if host == "tiktok.com" and (match := re.search(r"/(?:video|photo)/(\d{18,20})", parts.path)):
        return _from_ms((int(match[1]) >> 32) * 1000)
    if host == "instagram.com" and (match := re.search(r"/(?:p|reel|reels|tv)/([\w-]{11})(?:/|$)", parts.path)):
        number = int.from_bytes(base64.urlsafe_b64decode("A" + match[1]), "big")
        return _from_ms((number >> 23) + INSTAGRAM_EPOCH_MS)
    return None


def youtube_id(url: str) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        name = parts.path.strip("/")
    elif host in {"youtube.com", "youtube-nocookie.com"}:
        match = re.match(r"/(?:embed|shorts|live|v)/([\w-]{11})", parts.path)
        name = match[1] if match else parse_qs(parts.query).get("v", [""])[0]
    else:
        return None
    return name if YOUTUBE_ID.match(name) else None


def youtube_pictures(name: str) -> tuple[str, ...]:
    return tuple(f"https://i.ytimg.com/vi/{name}/{frame}.jpg" for frame in YOUTUBE_FRAMES)


def read_date(text: str) -> datetime | None:
    """ISO 8601 only. Forms like 03/04/2019 are skipped, because day and month could be swapped."""
    match = re.match(r"\s*(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?)?", text or "")
    if not match:
        return None
    try:
        made = datetime.fromisoformat(match[1] + (f"T{match[2]}{match[3] or ''}" if match[2] else ""))
    except ValueError:
        return None
    return made if OLDEST < made.replace(tzinfo=None) < datetime.now() + timedelta(days=2) else None


def _walk(node: Any, depth: int = 0) -> list[dict]:
    if depth > 6:
        return []
    if isinstance(node, list):
        return [item for child in node[:50] for item in _walk(child, depth + 1)]
    return [node, *_walk(node.get("@graph", []), depth + 1)] if isinstance(node, dict) else []


def _picture_urls(value: Any, depth: int = 0) -> list[str]:
    if depth > 4:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return _picture_urls(value.get("url") or value.get("contentUrl"), depth + 1)
    return [url for item in value[:10] for url in _picture_urls(item, depth + 1)] if isinstance(value, list) else []


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title, self.dates, self.lead, self.pictures, self.blocks = "", [], [], [], []
        self._inside = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        box = {key: value or "" for key, value in attrs}
        if tag in {"meta", "link"}:
            name = (box.get("property") or box.get("name") or box.get("itemprop") or "").lower()
            value = box.get("content") or box.get("href", "")
            if name in DATE_META:
                self.dates.append(value)
            elif name in PICTURE_META:
                self.lead.append(value)
            elif name == "og:title" and value:
                self.title = value
        elif tag == "time" and box.get("datetime") and "pubdate" in {*box, box.get("itemprop", "").lower().replace("published", "pubdate")}:
            self.dates.append(box["datetime"])
        elif tag in {"img", "source"}:
            sizes = (box.get("data-srcset") or box.get("srcset", "")).split(", ")
            self.pictures += [value for value in (box.get("data-src"), sizes[-1].strip().split(" ")[0], box.get("src")) if value]
        elif tag == "video" and box.get("poster"):
            self.lead.append(box["poster"])
        elif tag == "title" or (tag == "script" and "ld+json" in box.get("type", "").lower()):
            self._inside = tag
            self.blocks += [""] if tag == "script" else []

    def handle_endtag(self, tag: str) -> None:
        if tag == self._inside:
            self._inside = ""

    def handle_data(self, data: str) -> None:
        if self._inside == "title" and len(self.title) < 300:
            self.title += data
        elif self._inside == "script":
            self.blocks[-1] += data


def read_page(html: str, base: str) -> WebPage:
    reader = _Reader()
    reader.feed(html)
    dates, lead = list(reader.dates), list(reader.lead)
    for block in reader.blocks:
        try:
            nodes = _walk(json.loads(block, strict=False))
        except (ValueError, RecursionError):
            continue
        for node in nodes:
            dates += [value for key in ("datePublished", "uploadDate") if isinstance(value := node.get(key), str)]
            lead += [url for key in ("image", "thumbnailUrl") for url in _picture_urls(node.get(key))]
    found = [made for text in dates if (made := read_date(text))]

    def absolute(urls: list[str]) -> tuple[str, ...]:
        joined: dict[str, None] = {}
        for url in urls[:MAX_LISTED]:
            try:
                full = urljoin(base, url.strip())
                urlsplit(full)
            except ValueError:  # one broken address must not hide the others
                continue
            if full.startswith(("http://", "https://")):
                joined[full] = None
        return tuple(joined)

    own = absolute(lead)
    # The newest date is the safe choice: a page may also list the dates of older, linked stories.
    published = max(found, key=lambda made: made.replace(tzinfo=None), default=None)
    return WebPage(clean(reader.title, 200), published, own, tuple(url for url in absolute(reader.pictures) if url not in set(own)))
